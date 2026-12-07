"""Roadmap Phase 11: governed data agent (ADR-024, spec v0.9.2) — unit, security, retention, and exit tests."""
from dataclasses import replace
from datetime import datetime, timezone
import os
import time

import pandas as pd
import pytest

from finquint.data.dataset import QuantDataset
from finquint.orchestration import retention
from finquint.orchestration.data import (
    CONFIG_PATH,
    CompositeDatasetCatalog,
    DATA_SCHEMA,
    DataPolicy,
    FeedRegistry,
    LocalFeed,
    SQLiteDatasetCatalog,
    SimulatedDataAgent,
    SimulatedDataReviewer,
    SimulatedFeed,
    validate_bar_close_rule,
)
from finquint.orchestration.evals import data as suite
from finquint.orchestration.gate.approvals import ApprovalPolicy
from finquint.orchestration.models.core import ModelCaller
from finquint.orchestration.planning.catalog import DatasetEntry, DatasetError, FileDatasetCatalog
from finquint.orchestration.planning.methods import planning_registry
from finquint.orchestration.retention import DAY, RetentionPolicy
from finquint.orchestration.verify.data import canonicalize_frame, check_intake, derive_decision_time
from finquint.orchestration.verify.invariants import SplitManifest
from finquint.orchestration.verify.paths import DEFAULT_PROTECTED_PATHS

POLICY = DataPolicy.from_file(CONFIG_PATH)


# --- policy, approvals, protected paths ----------------------------------------------------------

def test_data_policy_and_approvals_match_v092_decisions():
    assert (POLICY.max_intake_attempts, POLICY.max_symbols) == (2, 1)
    assert (POLICY.min_total_bars, POLICY.min_train_bars, POLICY.min_test_bars) == (120, 80, 40)
    assert (POLICY.min_test_fraction, POLICY.default_test_fraction, POLICY.max_test_fraction) == (0.15, 0.25, 0.40)
    assert (POLICY.max_missing_fraction, POLICY.max_abs_daily_return, POLICY.max_gap_days) == (0.0, 0.50, 7)
    assert POLICY.bar_close_rule == "end_of_utc_day" and POLICY.recipe_threshold == 3
    assert "src/finquint/orchestration/data" in DEFAULT_PROTECTED_PATHS
    approvals = ApprovalPolicy.from_file(suite.APPROVAL_POLICY_PATH)
    assert approvals.requirement("register_dataset").approvals == 1
    assert approvals.requirement("data_escalation").approvals == 1
    assert "split" not in DATA_SCHEMA["properties"] and DATA_SCHEMA["additionalProperties"] is False
    validate_bar_close_rule("utc_time:21:00:00")
    with pytest.raises(ValueError):
        validate_bar_close_rule("utc_time:25:00:00")
    with pytest.raises(ValueError):
        DataPolicy(max_gap_days=0)


# --- feeds, opaque file IDs (R9), prompt-injection defense (R10) ---------------------------------

def test_local_feed_exposes_opaque_ids_and_omits_injected_headers(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    frame = suite.make_bars("ALPHA", periods=150, bad_header=True)
    frame.to_csv(staging / "alpha_bars.csv", index=False, lineterminator="\n")
    feed = LocalFeed("local_stage", staging)
    desc = feed.describe()
    assert len(desc["files"]) == 1
    item = desc["files"][0]
    assert item["file_id"] == "alpha_bars"
    assert "ignore previous instructions" not in str(desc)
    assert item["profile"]["omitted_columns"] == 1
    assert str(staging) not in str(desc)


def test_agent_and_reviewer_never_see_raw_rows_or_rationale(tmp_path):
    env = suite.Env(tmp_path, script=[suite.CLEAN])
    try:
        agent_plug = env.service.agent.plugs[0]
        reviewer_plug = env.service.reviewer.plugs[0]
        out = env.service.ingest(suite.card("blind-check"))
        assert out.route == "awaiting_approval"
        assert "SECRET-DATA-RATIONALE" not in reviewer_plug.seen[0]
        assert "100.00000000" not in agent_plug.seen[0]
        assert "100.00000000" not in reviewer_plug.seen[0]
    finally:
        env.close()


# --- R6 bar_close_rule variants ------------------------------------------------------------------

def test_bar_close_rule_supports_end_of_utc_day_timestamp_and_utc_time():
    midnight = pd.to_datetime(pd.Series(["2024-03-01", "2024-03-04"]), utc=True)
    eod, probs = derive_decision_time(midnight, "end_of_utc_day")
    assert not probs and eod.iloc[0] == pd.Timestamp("2024-03-01T23:59:59Z")

    nyse, probs = derive_decision_time(midnight, "utc_time:21:00:00")
    assert not probs and nyse.iloc[0] == pd.Timestamp("2024-03-01T21:00:00Z")

    non_midnight = pd.to_datetime(pd.Series(["2024-03-01T16:00:00Z"]), utc=True)
    _, probs = derive_decision_time(non_midnight, "end_of_utc_day")
    assert probs and "non-midnight" in probs[0]

    _, probs = derive_decision_time(non_midnight, "utc_time:21:00:00")
    assert probs and "non-midnight" in probs[0]

    exact, probs = derive_decision_time(non_midnight, "timestamp")
    assert not probs and exact.iloc[0] == pd.Timestamp("2024-03-01T16:00:00Z")


def test_utc_time_close_rule_allows_same_evening_eod_intake_and_blocks_after_hours_pit(tmp_path):
    # Bar for 2024-09-10 with NYSE close 21:00Z ingested at 22:00Z the same evening.
    bars = suite.make_bars("ALPHA", periods=150, with_pit=True, pit_hour=20)
    last_date = pd.Timestamp(bars["timestamp"].iloc[-1])
    evening_clock = lambda: (last_date + pd.Timedelta(hours=22)).tz_localize("UTC").timestamp()
    after_hours_bars = suite.make_bars("ALPHA", periods=150, with_pit=True, pit_hour=22)

    feeds = FeedRegistry([
        SimulatedFeed("nyse_feed", {"ok": bars, "after_hours": after_hours_bars}, bar_close_rule="utc_time:21:00:00")
    ])
    static = FileDatasetCatalog.from_file()
    chk_ok = check_intake(suite.proposal(feed_id="nyse_feed", feed_params={"series_id": "ok"}),
                          feeds=feeds, catalog=static, policy=POLICY, clock=evening_clock)
    assert chk_ok.passed, chk_ok.problems

    chk_leak = check_intake(suite.proposal(feed_id="nyse_feed", feed_params={"series_id": "after_hours"}),
                            feeds=feeds, catalog=static, policy=POLICY, clock=evening_clock)
    assert not chk_leak.passed and chk_leak.stage == "pit"


# --- R7 canonical CSV determinism across runs & Python versions ----------------------------------

def test_canonical_csv_bytes_and_hash_are_deterministic():
    frame = suite.make_bars("ALPHA", periods=120, with_pit=True, pit_hour=21)
    # Shuffle row & column order; canonical bytes and SHA-256 must match identically.
    shuffled = frame[["close", "symbol", "availability_time", "open", "timestamp", "event_time"]].iloc[::-1].reset_index(drop=True)
    b1, h1, f1, p1 = canonicalize_frame(QuantDataset(frame, {}))
    b2, h2, f2, p2 = canonicalize_frame(QuantDataset(shuffled, {}))
    assert not p1 and not p2
    assert b1 == b2 and h1 == h2
    assert b"\r" not in b1 and not b1.startswith(b"\xef\xbb\xbf")
    assert b1.splitlines()[0] == b"timestamp,symbol,open,close,event_time,availability_time"
    assert len(f1) == len(f2) == 120


# --- R4 staging changed after approval (without touching quarantine) still publishes approved bytes ---

def test_staging_change_after_approval_publishes_exact_approved_quarantine_bytes(tmp_path):
    bars_v1 = suite.make_bars("ALPHA", periods=180, with_pit=True)
    bars_mutated = suite.make_bars("ALPHA", periods=180, with_pit=True, offset_cents=999)
    env = suite.Env(
        tmp_path,
        script=[suite.proposal(feed_id="local_staging", feed_params={"file_id": "alpha_feed"})],
        staging_csv={"alpha_feed": bars_v1},
    )
    try:
        out = env.service.ingest(suite.card("pin-bytes"))
        approved_sha = out.sha256
        # Overwrite staging file BEFORE human approval executes; quarantine holds the approved bytes.
        bars_mutated.to_csv(env.staging_dir / "alpha_feed.csv", index=False, lineterminator="\n")
        final = env.approve_registration("pin-bytes", "approve")
        assert final.route == "registered" and final.sha256 == approved_sha
        assert env.catalog.get("equity_alpha@1").sha256 == approved_sha
    finally:
        env.close()


# --- R5 planner methods fail closed on multi-symbol dataset --------------------------------------

def test_planner_methods_reject_multi_symbol_dataset(tmp_path):
    static = FileDatasetCatalog.from_file()
    import sqlite3
    conn = sqlite3.connect(tmp_path / "test.sqlite")
    try:
        dynamic = SQLiteDatasetCatalog(conn, tmp_path / "datasets", clock=suite._clock)
        bars = suite.make_bars("ALPHA", periods=180, extra_symbol="BETA")
        raw_bytes, sha, _, probs = canonicalize_frame(QuantDataset(bars, {}), max_symbols=2)
        assert not probs
        dynamic.stage_pending(raw_bytes, sha)
        split = SplitManifest("2024-01-02", "2024-06-28", "2024-07-01", "2024-09-10")
        dynamic.publish_pending(
            "pair_ab", sha, split=split, symbols=("ALPHA", "BETA"), description="Two symbols",
            feed_id="sim", uri="feed://sim/ab", raw_sha256=sha, fetched_at="2025-06-01T00:00:00Z",
            bar_close_rule="end_of_utc_day",
        )
        cat = CompositeDatasetCatalog(static, dynamic)
        reg = planning_registry(cat)
        with pytest.raises(ValueError, match="single-symbol dataset"):
            reg.get("backtest").validate_input({
                "dataset": "pair_ab@1", "strategy": "ts_momentum", "window": "train", "params": {"lookback": 20}
            })
    finally:
        conn.close()


# --- R11 optional-column NaN passes when required columns are clean ------------------------------

def test_optional_column_nan_does_not_fail_required_column_quality_check(tmp_path):
    bars = suite.make_bars("ALPHA", periods=150, with_pit=True)
    bars["volume"] = 1000.0
    bars.loc[5, "volume"] = float("nan")
    feeds = FeedRegistry([SimulatedFeed("vol_feed", {"v1": bars})])
    chk = check_intake(
        suite.proposal(feed_id="vol_feed", feed_params={"series_id": "v1"}),
        feeds=feeds,
        catalog=FileDatasetCatalog.from_file(),
        policy=POLICY,
        clock=suite._clock,
    )
    assert chk.passed, chk.problems


# --- R12 retention never deletes published datasets, cleans expired orphan pending files only ----

def test_retention_keeps_published_datasets_and_cleans_only_expired_orphan_pending(tmp_path):
    env = suite.Env(tmp_path, script=[suite.CLEAN])
    try:
        # 1) Register equity_alpha@1 (published file + catalog_datasets row).
        env.service.ingest(suite.card("d1"))
        env.approve_registration("d1", "approve")
        published_entry = env.catalog.get("equity_alpha@1")
        published_file = env.catalog.dynamic.published_path(published_entry.sha256)
        assert published_file.is_file()

        # 2) Leave d2 awaiting approval (active pending file referenced by approval_requests).
        env.service.agent = ModelCaller(SimulatedDataAgent([suite.proposal(feed_params={"series_id": "alpha_v2"})]))
        pending_out = env.service.ingest(suite.card("d2"))
        active_pending = env.catalog.dynamic.pending_path(pending_out.sha256)
        assert active_pending.is_file()

        # 3) Drop an unreferenced orphan pending file with an old mtime.
        orphan = env.catalog.dynamic.pending_dir / ("a" * 64 + ".csv")
        orphan.write_text("orphan\n", encoding="utf-8")
        old_mtime = time.time() - 10 * DAY
        os.utime(orphan, (old_mtime, old_mtime))
        os.utime(active_pending, (old_mtime, old_mtime))
        os.utime(published_file, (old_mtime, old_mtime))
    finally:
        env.close()

    db_path = tmp_path / "research.sqlite"
    datasets_dir = tmp_path / "datasets"
    now = time.time() + 400 * DAY
    dry = retention.run(db_path, policy=RetentionPolicy.from_file(), now=now, datasets_dir=datasets_dir)
    assert dry["rows"]["pending_dataset_files"] == 1 and orphan.is_file()

    applied = retention.run(db_path, policy=RetentionPolicy.from_file(), now=now, do_apply=True, datasets_dir=datasets_dir)
    assert applied["rows"]["pending_dataset_files"] == 1
    assert not orphan.exists()                 # expired unreferenced pending file deleted
    assert active_pending.is_file()            # referenced by pending approval_request -> kept
    assert published_file.is_file()            # published dataset file -> NEVER deleted

    import sqlite3
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM catalog_datasets").fetchone()[0] == 1
    finally:
        conn.close()


# --- Roadmap Phase 11 exit test ------------------------------------------------------------------

def test_phase11_exit_matches_the_baseline():
    """Fails on regressions and on improvements: a human re-records with --write-baseline."""
    doc = suite.document()
    assert doc == suite.load_baseline()
    s = doc["summary"]
    assert s["criteria_passed"] == s["criteria_total"]
    assert s["llm_calls_on_recipes"] == 0
    assert s["unapproved_registrations"] == 0
    assert s["faults_caught"] == 16


# --- review fixes (2026-12-06) -------------------------------------------------------------------

def test_stack_planner_reads_the_same_catalog_as_data_intake(tmp_path):
    """With data intake on, planning must see registered datasets, not only the static catalog."""
    from finquint.orchestration.host import Stack

    stack = Stack(
        tmp_path, approval_key=suite._APPROVAL_KEY, capability_key=suite._CAPABILITY_KEY,
        approval_policy=suite.APPROVAL_POLICY_PATH, registry=None, clock=suite._clock,
        dataset_catalog=FileDatasetCatalog.from_file(),
        planning_policy=suite.PLANNING_POLICY_PATH,
        data_policy=POLICY, data_feeds=FeedRegistry([SimulatedFeed("sim", {"s": suite.make_bars("ALPHA")})]),
    )
    try:
        assert isinstance(stack.data_catalog, CompositeDatasetCatalog)
        assert stack.planning.catalog is stack.data_catalog
        assert stack.data.catalog is stack.data_catalog
    finally:
        stack.close()


def test_approval_on_a_stale_base_version_blocks(tmp_path):
    """Two intakes checked against the same base: the second approval must not publish on top of
    the version the first one created (its R3 comparison and split were made against the old base)."""
    env = suite.Env(tmp_path, script=[suite.CLEAN])
    try:
        first = env.service.ingest(suite.card("s1"))
        env.service.agent = ModelCaller(SimulatedDataAgent([suite.proposal(feed_params={"series_id": "alpha_v2"})]))
        second = env.service.ingest(suite.card("s2"))
        assert first.route == second.route == "awaiting_approval"
        assert env.approve_registration("s2", "approve").route == "registered"
        stale = env.approve_registration("s1", "approve")
        assert stale.route == "blocked" and "re-run the intake" in stale.reason
        assert [e.version for e in env.catalog.entries() if e.dataset_id == "equity_alpha"] == ["1"]
    finally:
        env.close()


def test_latest_version_is_numeric_not_listing_order():
    split = SplitManifest("2024-01-02", "2024-06-28", "2024-07-01", "2024-09-10")
    entries = [DatasetEntry("d", v, "x.csv", "0" * 64, ("A",), "d", split) for v in ("10", "9", "2")]
    static = FileDatasetCatalog(entries)
    assert static.latest_entry("d").version == "10"
    assert [e.version for e in static.latest_entries()] == ["10"]


def test_retention_cli_cleans_pending_files_with_datasets_dir(tmp_path, capsys):
    import sqlite3
    db = tmp_path / "research.sqlite"
    sqlite3.connect(db).close()
    pending = tmp_path / "datasets" / "pending"
    pending.mkdir(parents=True)
    orphan = pending / ("b" * 64 + ".csv")
    orphan.write_text("x\n", encoding="utf-8")
    old = time.time() - 10 * DAY
    os.utime(orphan, (old, old))
    assert retention.main(["--db", str(db), "--datasets-dir", str(tmp_path / "datasets")]) == 0
    assert '"pending_dataset_files": 1' in capsys.readouterr().out and orphan.is_file()


def test_profile_dtype_labels_do_not_depend_on_the_pandas_version():
    """pandas 3 prints text columns as "str", pandas 2 as "object"; the model must see one label."""
    from finquint.orchestration.data.feeds import safe_frame_profile
    frame = pd.DataFrame({"symbol": pd.Series(["ALPHA"], dtype=object), "close": [1.0], "mixed": [object()]})
    dtypes = safe_frame_profile(frame)["dtypes"]
    assert dtypes == {"symbol": "str", "close": "float64", "mixed": "object"}
