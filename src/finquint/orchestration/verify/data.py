"""Deterministic data-intake checks (roadmap Phase 11, ADR-024, spec v0.9.2).

Everything here is deterministic host code. The intake pipeline normalizes and serializes canonical
CSV bytes, then re-reads the canonical bytes so every check (schema, quality, PIT, coverage/anomalies,
and split discipline) runs on the exact frame that will be hashed and returned by DatasetCatalog.load().

Stages (in order; first failing stage labels the attempt):
  scope     valid dataset_id, disjoint from static catalog, registered feed_id, path-free params,
            description <= 400 chars, valid feed params
  schema    required columns, column-name regex, symbol regex, no non-numeric non-PIT columns,
            max_symbols cap, positive finite prices, canonical serialization + validate_bars()
  quality   required-column missing fraction & duplicate (timestamp, symbol) via DataQualityCheck
  pit       host-derived decision_time (per-feed bar_close_rule; non-midnight fail-closed on date rules),
            PointInTimeCheck when PIT columns present, and decision_time <= clock()
  anomaly   per-symbol bar count >= min_total_bars, calendar gaps <= max_gap_days,
            close-to-close abs returns <= max_abs_daily_return
  split     host-derived SplitManifest (card dates > anchored refresh > policy default_test_fraction),
            train/test bar counts and test_fraction within policy bounds
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import io
from math import isfinite
import re
import time

import pandas as pd

from finquint.backtesting import validate_bars
from finquint.data.dataset import QuantDataset
from finquint.data.interfaces import DataProvider
from finquint.data.stages import LoadDataStage, NormalizeDataStage, ValidateDataStage
from finquint.data.validation import Schema
from finquint.evaluation.checks import DataQualityCheck, PointInTimeCheck
from finquint.evaluation.core import EvaluationContext
from finquint.pipeline import QuantPipeline

from ..data.feeds import COLUMN_NAME_RE, FeedError, SYMBOL_RE
from ..data.policy import validate_bar_close_rule
from .invariants import SplitManifest

DATASET_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{2,39}$")
REQUIRED_BAR_COLUMNS = ("timestamp", "symbol", "open", "close")
PIT_COLUMNS = ("event_time", "availability_time")
MAX_DESCRIPTION = 400
_UTC_TIME_RE = re.compile(r"^utc_time:(\d{2}):(\d{2}):(\d{2})$")


@dataclass(frozen=True)
class DataCheck:
    passed: bool
    stage: str
    problems: tuple
    canonical_bytes: bytes | None = None
    sha256: str | None = None
    split: SplitManifest | None = None
    symbols: tuple = ()
    profile: dict | None = None
    raw_sha256: str | None = None
    uri: str | None = None
    fetched_at: str | None = None
    bar_close_rule: str | None = None


class _MemoryProvider(DataProvider):
    def __init__(self, dataset):
        self._dataset = dataset

    def load(self) -> QuantDataset:
        return self._dataset


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _has_path_chars(value):
    for text in _strings(value):
        if "/" in text or "\\" in text or ".." in text or "\0" in text or ":" in text:
            return text
    return None


def _utc_series(series, name, problems):
    try:
        parsed = pd.to_datetime(series, utc=True, errors="raise")
    except Exception as exc:
        problems.append(f"schema: column {name!r} has unparseable timestamps: {exc}")
        return None
    if parsed.isna().any():
        problems.append(f"schema: column {name!r} contains missing timestamps")
        return None
    return parsed


def _format_utc(series):
    return series.dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def derive_decision_time(timestamps, rule):
    """Derive per-bar decision_time from bar timestamps under a host bar_close_rule (R6)."""
    validate_bar_close_rule(rule)
    if rule == "timestamp":
        return timestamps, []
    non_midnight = timestamps != timestamps.dt.normalize()
    if non_midnight.any():
        return None, [
            f"pit: bar_close_rule {rule!r} requires date-stamped midnight UTC bars, "
            f"but {int(non_midnight.sum())} bar(s) carry non-midnight times"
        ]
    if rule == "end_of_utc_day":
        return timestamps.dt.normalize() + pd.Timedelta(days=1) - pd.Timedelta(seconds=1), []
    match = _UTC_TIME_RE.match(rule)
    hh, mm, ss = (int(x) for x in match.groups())
    offset = pd.Timedelta(hours=hh, minutes=mm, seconds=ss)
    return timestamps.dt.normalize() + offset, []


def canonicalize_frame(dataset, *, column_mapping=None, symbols=None, max_symbols=1, max_missing_fraction=0.0):
    """Run the intake QuantPipeline and emit canonical CSV bytes + SHA-256 + re-read frame (R7, R10)."""
    problems = []
    frame = dataset.data.copy()
    if column_mapping:
        if not isinstance(column_mapping, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in column_mapping.items()
        ):
            return None, None, None, ("schema: column_mapping must map source column names to strings",)
        for src_col, dst_col in column_mapping.items():
            if not COLUMN_NAME_RE.match(dst_col):
                problems.append(f"schema: invalid target column name {dst_col!r}")
        if problems:
            return None, None, None, tuple(problems)
        frame = frame.rename(columns=column_mapping)

    # Validate column names strictly (R10) before normalization.
    bad_cols = [str(c) for c in frame.columns if not COLUMN_NAME_RE.match(str(c))]
    if bad_cols:
        return None, None, None, (f"schema: {len(bad_cols)} column name(s) fail the safe column-name pattern",)

    if len(set(frame.columns)) != len(frame.columns):
        return None, None, None, ("schema: duplicate column names after mapping",)

    # Run through QuantPipeline (LoadDataStage -> NormalizeDataStage -> ValidateDataStage).
    schema = Schema(required_columns=REQUIRED_BAR_COLUMNS, non_null_columns=())
    pipeline = (
        QuantPipeline("data_intake")
        .add(LoadDataStage(_MemoryProvider(QuantDataset(frame, dict(dataset.metadata)))))
        .add(NormalizeDataStage())
        .add(ValidateDataStage(schema))
    )
    try:
        normalized = pipeline.run().data.data.copy()
    except Exception as exc:
        return None, None, None, (f"schema: {exc}",)

    if normalized.empty:
        return None, None, None, ("schema: dataset has no rows",)

    # Validate symbol format strictly (R10) before optional filtering.
    if normalized["symbol"].isna().any():
        return None, None, None, ("quality: missing values in required column 'symbol'",)
    normalized["symbol"] = normalized["symbol"].astype(str).str.strip()
    bad_syms = [s for s in normalized["symbol"].unique() if not SYMBOL_RE.match(s)]
    if bad_syms:
        return None, None, None, (f"schema: {len(bad_syms)} symbol(s) fail the allowed symbol pattern",)

    if symbols is not None:
        if not isinstance(symbols, list) or not symbols or not all(isinstance(s, str) for s in symbols):
            return None, None, None, ("schema: symbols filter must be a non-empty list of strings",)
        invalid_req = [s for s in symbols if not SYMBOL_RE.match(s)]
        if invalid_req:
            return None, None, None, ("schema: requested symbols contain invalid symbol names",)
        normalized = normalized[normalized["symbol"].isin(set(symbols))].reset_index(drop=True)
        if normalized.empty:
            return None, None, None, ("schema: symbols filter matched zero rows",)

    unique_syms = sorted(normalized["symbol"].unique().tolist())
    if len(unique_syms) > max_symbols:
        return None, None, None, (f"scope: dataset has {len(unique_syms)} symbols; max_symbols is {max_symbols}",)

    # Check required missing values via unchanged DataQualityCheck BEFORE coercion hides errors (R11).
    req_subset = normalized[list(REQUIRED_BAR_COLUMNS)].copy()
    dq = DataQualityCheck(key_columns=("timestamp", "symbol"), max_missing_fraction=max_missing_fraction).evaluate(
        EvaluationContext(req_subset)
    )
    # Defer exact max_missing_fraction comparison to check_intake; here check parseability/numeric types.

    # Reject non-numeric columns outside required + PIT (R10).
    present_pit = [c for c in PIT_COLUMNS if c in normalized.columns]
    if len(present_pit) == 1:
        return None, None, None, ("pit: both event_time and availability_time are required when PIT data is provided",)
    extra_cols = sorted(set(normalized.columns) - set(REQUIRED_BAR_COLUMNS) - set(present_pit))
    for col in ("open", "close", *extra_cols):
        try:
            coerced = pd.to_numeric(normalized[col], errors="raise")
        except Exception:
            if col in ("open", "close"):
                problems.append(f"schema: price column {col!r} must be numeric")
            else:
                problems.append(f"schema: non-numeric column {col!r} is not allowed")
            continue
        if col in ("open", "close"):
            if coerced.isna().any():
                continue  # caught by quality check
            if not all(isfinite(float(v)) for v in coerced):
                problems.append(f"schema: price column {col!r} contains non-finite values")
            elif (coerced <= 0).any():
                problems.append(f"schema: price column {col!r} must be strictly positive")
        else:
            non_null = coerced.dropna()
            if not all(isfinite(float(v)) for v in non_null):
                problems.append(f"schema: numeric column {col!r} contains non-finite values")
        normalized[col] = coerced.astype(float)

    ts = _utc_series(normalized["timestamp"], "timestamp", problems)
    pit_parsed = {}
    for col in present_pit:
        parsed = _utc_series(normalized[col], col, problems)
        if parsed is not None:
            pit_parsed[col] = parsed

    if problems:
        return None, None, None, tuple(problems)

    # Check required quality now so missing/duplicate values report stage='quality' cleanly before validate_bars.
    if not dq.passed:
        return None, None, None, (f"quality: {dq.evidence}",)

    normalized["timestamp"] = ts
    for col, parsed in pit_parsed.items():
        normalized[col] = parsed

    # Sort deterministically by (timestamp, symbol), fix column order, format UTC ISO + %.8f (R7).
    ordered_cols = list(REQUIRED_BAR_COLUMNS) + present_pit + extra_cols
    normalized = normalized.sort_values(["timestamp", "symbol"], kind="mergesort").reset_index(drop=True)
    out = normalized[ordered_cols].copy()
    out["timestamp"] = _format_utc(out["timestamp"])
    for col in present_pit:
        out[col] = _format_utc(out[col])

    csv_text = out.to_csv(index=False, lineterminator="\n", float_format="%.8f")
    canonical_bytes = csv_text.encode("utf-8")
    digest = sha256(canonical_bytes).hexdigest()

    # Re-read from canonical bytes so every downstream check runs on the exact load() frame (R7).
    reread = pd.read_csv(io.BytesIO(canonical_bytes))
    try:
        validated = validate_bars(reread)
    except Exception as exc:
        return None, None, None, (f"schema: validate_bars failed on canonical CSV: {exc}",)
    for col in present_pit:
        validated[col] = pd.to_datetime(validated[col], utc=True, errors="raise")

    return canonical_bytes, digest, validated, ()


def derive_split(frame, *, policy, card_split=None, previous_entry=None):
    """Derive and validate SplitManifest from card dates, anchored previous version, or policy (R8)."""
    dates = sorted(frame["timestamp"].unique().tolist())
    if len(dates) < 2:
        return None, ("split: need at least 2 distinct bar timestamps to form a train/test split",)

    if card_split is not None:
        try:
            manifest = SplitManifest.from_dict(card_split)
        except Exception as exc:
            return None, (f"split: invalid TaskCard split: {exc}",)
    elif previous_entry is not None:
        prev = previous_entry.split
        earliest_ts = pd.Timestamp(dates[0])
        latest_ts = pd.Timestamp(dates[-1])
        if earliest_ts > prev.train_start:
            return None, ("split: refresh starts after the anchored train_start",)
        if latest_ts < prev.test_start:
            return None, ("split: refresh ends before the anchored test_start",)
        try:
            manifest = SplitManifest(
                prev.train_start,
                prev.train_end,
                prev.test_start,
                latest_ts,
                version=str(int(previous_entry.version) + 1) if previous_entry.version.isdigit() else prev.version,
            )
        except Exception as exc:
            return None, (f"split: could not anchor refresh split: {exc}",)
    else:
        n_test = max(policy.min_test_bars, round(len(dates) * policy.default_test_fraction))
        split_idx = len(dates) - n_test
        if split_idx < 1 or split_idx >= len(dates):
            return None, (f"split: cannot form split from {len(dates)} dates with min_test_bars={policy.min_test_bars}",)
        manifest = SplitManifest(dates[0], dates[split_idx - 1], dates[split_idx], dates[-1], version="1")

    # Enforce anchoring invariant on refreshes when explicit card_split is NOT provided (already anchored above),
    # and check per-window counts & test_fraction bounds.
    problems = []
    train = frame[(frame["timestamp"] >= manifest.train_start) & (frame["timestamp"] <= manifest.train_end)]
    test = frame[(frame["timestamp"] >= manifest.test_start) & (frame["timestamp"] <= manifest.test_end)]
    train_dates = int(train["timestamp"].nunique())
    test_dates = int(test["timestamp"].nunique())
    total_dates = train_dates + test_dates
    if train_dates < policy.min_train_bars:
        problems.append(f"split: train window has {train_dates} bars; minimum is {policy.min_train_bars}")
    if test_dates < policy.min_test_bars:
        problems.append(f"split: test window has {test_dates} bars; minimum is {policy.min_test_bars}")
    if total_dates > 0:
        frac = test_dates / total_dates
        if frac < policy.min_test_fraction:
            problems.append(
                f"split: test fraction {frac:.3f} is below policy minimum {policy.min_test_fraction:.3f}"
            )
        if frac > policy.max_test_fraction:
            problems.append(
                f"split: test fraction {frac:.3f} exceeds policy maximum {policy.max_test_fraction:.3f} "
                "(human split roll required)"
            )
    if problems:
        return None, tuple(problems)
    return manifest, ()


def check_intake(
    proposal,
    *,
    feeds,
    catalog,
    policy,
    card_split=None,
    clock=time.time,
    bar_close_rule_override=None,
):
    """Run deterministic intake checks on a proposal (agent or recipe) and return DataCheck."""
    if not isinstance(proposal, dict):
        return DataCheck(False, "scope", ("scope: proposal must be an object",))

    # --- 1. Scope ---
    scope_problems = []
    dataset_id = proposal.get("dataset_id")
    if not isinstance(dataset_id, str) or not DATASET_ID_RE.match(dataset_id):
        scope_problems.append(
            f"scope: dataset_id {dataset_id!r} must match ^[a-z][a-z0-9_-]{{2,39}}$"
        )
    elif hasattr(catalog, "is_static_id") and catalog.is_static_id(dataset_id):
        scope_problems.append(
            f"scope: dataset_id {dataset_id!r} collides with the protected static catalog"
        )

    description = proposal.get("description")
    if not isinstance(description, str) or not description.strip() or len(description) > MAX_DESCRIPTION:
        scope_problems.append(
            f"scope: description must be non-empty text of at most {MAX_DESCRIPTION} characters"
        )

    feed_id = proposal.get("feed_id")
    feed_params = proposal.get("feed_params")
    bad_path = _has_path_chars(feed_params)
    if bad_path is not None:
        scope_problems.append(f"scope: feed_params value {bad_path!r} looks like a path; feeds use opaque IDs")

    feed = None
    if not isinstance(feed_id, str):
        scope_problems.append("scope: feed_id must be a string")
    else:
        try:
            feed = feeds.get(feed_id)
        except FeedError as exc:
            scope_problems.append(f"scope: {exc}")

    if feed is not None and not scope_problems:
        try:
            feed.validate_params(feed_params)
        except FeedError as exc:
            scope_problems.append(f"scope: {exc}")

    if scope_problems:
        return DataCheck(False, "scope", tuple(scope_problems))

    # --- Fetch from host feed ---
    try:
        fetched = feed.fetch(feed_params, clock=clock)
    except Exception as exc:
        return DataCheck(False, "scope", (f"scope: feed fetch failed: {exc}",))

    # --- 2. Canonicalize & Schema / Quality ---
    canonical_bytes, digest, frame, probs = canonicalize_frame(
        fetched.dataset,
        column_mapping=proposal.get("column_mapping"),
        symbols=proposal.get("symbols"),
        max_symbols=policy.max_symbols,
        max_missing_fraction=policy.max_missing_fraction,
    )
    if probs:
        stage = probs[0].split(":", 1)[0]
        return DataCheck(False, stage, probs, raw_sha256=fetched.raw_sha256, uri=fetched.uri, fetched_at=fetched.fetched_at)

    # Re-run DataQualityCheck on the re-read canonical required-column subset (R7, R11).
    dq = DataQualityCheck(
        key_columns=("timestamp", "symbol"),
        max_missing_fraction=policy.max_missing_fraction,
    ).evaluate(EvaluationContext(frame[list(REQUIRED_BAR_COLUMNS)]))
    if not dq.passed:
        return DataCheck(False, "quality", (f"quality: {dq.evidence}",), canonical_bytes, digest)

    # --- 3. Point-in-time & clock (R6) ---
    rule = bar_close_rule_override or fetched.bar_close_rule or policy.bar_close_rule
    try:
        validate_bar_close_rule(rule)
    except ValueError as exc:
        return DataCheck(False, "pit", (f"pit: {exc}",), canonical_bytes, digest)

    decision_time, pit_probs = derive_decision_time(frame["timestamp"], rule)
    if pit_probs:
        return DataCheck(False, "pit", tuple(pit_probs), canonical_bytes, digest)

    now_ts = pd.Timestamp(datetime.fromtimestamp(float(clock()), tz=timezone.utc))
    future_count = int((decision_time > now_ts).sum())
    if future_count > 0:
        return DataCheck(
            False,
            "pit",
            (f"pit: {future_count} bar(s) have derived close time after current clock {now_ts.isoformat()}",),
            canonical_bytes,
            digest,
        )

    has_pit = all(col in frame.columns for col in PIT_COLUMNS)
    if has_pit:
        pit_frame = frame[list(PIT_COLUMNS)].copy()
        pit_frame["decision_time"] = decision_time
        pit_res = PointInTimeCheck().evaluate(EvaluationContext(pit_frame))
        if not pit_res.passed:
            return DataCheck(False, "pit", (f"pit: {pit_res.evidence}",), canonical_bytes, digest)

    # --- 4. Coverage & Anomalies (per symbol, R11) ---
    anomaly_problems = []
    symbols = tuple(sorted(frame["symbol"].unique().tolist()))
    per_symbol_stats = {}
    for sym in symbols:
        sub = frame[frame["symbol"] == sym].sort_values("timestamp", kind="mergesort").reset_index(drop=True)
        count = len(sub)
        if count < policy.min_total_bars:
            anomaly_problems.append(
                f"anomaly: symbol {sym} has {count} bars; minimum is {policy.min_total_bars}"
            )
        diffs = sub["timestamp"].diff().dropna().dt.total_seconds() / 86400.0
        max_gap = float(diffs.max()) if not diffs.empty else 0.0
        if max_gap > policy.max_gap_days:
            anomaly_problems.append(
                f"anomaly: symbol {sym} has calendar gap of {max_gap:.1f} days; maximum is {policy.max_gap_days}"
            )
        rets = sub["close"].pct_change().dropna().abs()
        max_jump = float(rets.max()) if not rets.empty else 0.0
        if max_jump > policy.max_abs_daily_return:
            anomaly_problems.append(
                f"anomaly: symbol {sym} has single-bar return jump {max_jump:.4f}; "
                f"maximum is {policy.max_abs_daily_return:.4f}"
            )
        per_symbol_stats[sym] = {
            "bars": count,
            "start": sub["timestamp"].min().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end": sub["timestamp"].max().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "min_close": round(float(sub["close"].min()), 6),
            "max_close": round(float(sub["close"].max()), 6),
            "max_gap_days": round(max_gap, 2),
            "max_abs_daily_return": round(max_jump, 6),
        }
    if anomaly_problems:
        return DataCheck(False, "anomaly", tuple(anomaly_problems), canonical_bytes, digest)

    # --- 5. Split Discipline (R8) ---
    previous = catalog.latest_entry(dataset_id) if hasattr(catalog, "latest_entry") else None
    split, split_problems = derive_split(frame, policy=policy, card_split=card_split, previous_entry=previous)
    if split_problems:
        return DataCheck(False, "split", split_problems, canonical_bytes, digest)

    train_n = int(frame[(frame["timestamp"] >= split.train_start) & (frame["timestamp"] <= split.train_end)]["timestamp"].nunique())
    test_n = int(frame[(frame["timestamp"] >= split.test_start) & (frame["timestamp"] <= split.test_end)]["timestamp"].nunique())
    profile = {
        "dataset_id": dataset_id,
        "feed_id": feed_id,
        "uri": fetched.uri,
        "description": description.strip(),
        "symbols": list(symbols),
        "total_rows": int(len(frame)),
        "columns": list(frame.columns),
        "pit_columns_validated": has_pit,
        "bar_close_rule": rule,
        "per_symbol": per_symbol_stats,
        "split": split.to_dict(),
        "split_digest": split.digest(),
        "train_bars": train_n,
        "test_bars": test_n,
        "test_fraction": round(test_n / max(train_n + test_n, 1), 4),
        "sha256": digest,
        "raw_sha256": fetched.raw_sha256,
        "refresh_of": previous.ref if previous is not None else None,
    }
    return DataCheck(
        passed=True,
        stage="passed",
        problems=(),
        canonical_bytes=canonical_bytes,
        sha256=digest,
        split=split,
        symbols=symbols,
        profile=profile,
        raw_sha256=fetched.raw_sha256,
        uri=fetched.uri,
        fetched_at=fetched.fetched_at,
        bar_close_rule=rule,
    )


__all__ = [
    "DATASET_ID_RE",
    "DataCheck",
    "MAX_DESCRIPTION",
    "PIT_COLUMNS",
    "REQUIRED_BAR_COLUMNS",
    "canonicalize_frame",
    "check_intake",
    "derive_decision_time",
    "derive_split",
]
