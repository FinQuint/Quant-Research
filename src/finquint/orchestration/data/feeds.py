"""Host-owned data feeds (roadmap Phase 11, ADR-024).

The data agent chooses a registered feed_id and opaque parameters; it never receives credentials,
raw OS paths, arbitrary URLs, or raw data rows. Every feed's describe() returns validated metadata
only (column names matching COLUMN_NAME_RE, malformed headers counted but never printed).
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
import time

import pandas as pd

from finquint.autonomous.models import identifier
from finquint.data.connectors import CSVProvider, JSONProvider, ParquetProvider
from finquint.data.dataset import QuantDataset

from .policy import validate_bar_close_rule

FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
COLUMN_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
SYMBOL_RE = re.compile(r"^[A-Z0-9._-]{1,16}$")

_PROVIDERS = {
    ".csv": CSVProvider,
    ".parquet": ParquetProvider,
    ".json": JSONProvider,
    ".jsonl": JSONProvider,
}


class FeedError(ValueError):
    """Unknown feed, bad feed parameters, or staging confinement failure."""


@dataclass(frozen=True)
class FetchedFeed:
    dataset: QuantDataset
    uri: str
    raw_sha256: str
    fetched_at: str
    bar_close_rule: str | None = None


def _iso_utc(epoch):
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dtype_name(series):
    """dtype label that is the same under pandas 2 and 3: text columns are "str" (pandas 3 prints
    "str", pandas 2 "object"), so what a model sees does not depend on the installed pandas."""
    if pd.api.types.is_string_dtype(series.dtype) and not pd.api.types.is_object_dtype(series.dtype):
        return "str"
    if pd.api.types.is_object_dtype(series.dtype):
        values = series.dropna()
        return "str" if values.map(lambda v: isinstance(v, str)).all() else "object"
    return str(series.dtype)


def safe_frame_profile(frame):
    """Host-computed metadata profile safe to show to models (R10: zero raw rows, validated names)."""
    valid_cols, omitted = [], 0
    dtypes = {}
    for col in frame.columns:
        name = str(col)
        if COLUMN_NAME_RE.match(name):
            valid_cols.append(name)
            dtypes[name] = _dtype_name(frame[col])
        else:
            omitted += 1
    profile = {
        "row_count": int(len(frame)),
        "columns": valid_cols,
        "dtypes": dtypes,
        "omitted_columns": omitted,
    }
    if "symbol" in frame.columns and "symbol" in valid_cols:
        raw_syms = frame["symbol"].dropna().astype(str).unique().tolist()
        valid_syms = sorted(s for s in raw_syms if SYMBOL_RE.match(s))
        profile["symbols"] = valid_syms
        profile["invalid_symbol_count"] = len(raw_syms) - len(valid_syms)
    return profile


class DataFeed:
    """Host-owned feed interface. Live external connectors plug in behind this later."""

    def __init__(self, feed_id, description, *, bar_close_rule=None):
        identifier(feed_id)
        if not isinstance(description, str) or not description.strip():
            raise ValueError("feed description is required")
        if bar_close_rule is not None:
            validate_bar_close_rule(bar_close_rule)
        self.feed_id = feed_id
        self.description = description.strip()
        self.bar_close_rule = bar_close_rule

    def describe(self):
        raise NotImplementedError

    def validate_params(self, params):
        raise NotImplementedError

    def fetch(self, params, *, clock=time.time):
        raise NotImplementedError


class LocalFeed(DataFeed):
    """Staging-directory feed reading CSV/Parquet/JSON via finquint.data.connectors.

    Files are addressed strictly by opaque path-free file_id (R9), never by path.
    """

    def __init__(self, feed_id, staging_dir, *, description="Local staging feed", bar_close_rule=None):
        super().__init__(feed_id, description, bar_close_rule=bar_close_rule)
        self.staging_dir = Path(staging_dir).resolve()

    def _index(self):
        if not self.staging_dir.is_dir():
            return {}
        found = {}
        for path in sorted(self.staging_dir.iterdir()):
            if not path.is_file():
                continue
            ext = path.suffix.lower()
            if ext not in _PROVIDERS:
                continue
            file_id = path.stem
            if not FILE_ID_RE.match(file_id):
                continue
            resolved = path.resolve()
            if self.staging_dir not in resolved.parents:
                continue
            if file_id in found:
                # Deterministic tie-break: disambiguate with extension without slashes/dots.
                file_id = f"{file_id}_{ext.lstrip('.')}"
                if not FILE_ID_RE.match(file_id) or file_id in found:
                    continue
            found[file_id] = resolved
        return found

    def _load_path(self, path):
        provider_cls = _PROVIDERS[path.suffix.lower()]
        return provider_cls(path).load()

    def describe(self):
        files = []
        for file_id, path in sorted(self._index().items()):
            raw = path.read_bytes()
            raw_hash = sha256(raw).hexdigest()
            item = {
                "file_id": file_id,
                "format": path.suffix.lower().lstrip("."),
                "size_bytes": len(raw),
                "raw_sha256": raw_hash,
            }
            try:
                ds = self._load_path(path)
                item["profile"] = safe_frame_profile(ds.data)
            except Exception:
                item["profile"] = {"unreadable": True}
            files.append(item)
        return {
            "feed_id": self.feed_id,
            "description": self.description,
            "bar_close_rule": self.bar_close_rule,
            "param_schema": {"file_id": "opaque staging file_id from files[]"},
            "files": files,
        }

    def validate_params(self, params):
        if not isinstance(params, dict) or set(params) != {"file_id"}:
            raise FeedError("LocalFeed requires exactly {'file_id': <id>}")
        fid = params.get("file_id")
        if not isinstance(fid, str) or not FILE_ID_RE.match(fid):
            raise FeedError(f"invalid file_id: {fid!r}")
        if fid not in self._index():
            raise FeedError(f"file_id {fid!r} is not in feed {self.feed_id!r}")

    def fetch(self, params, *, clock=time.time):
        self.validate_params(params)
        fid = params["file_id"]
        path = self._index()[fid]
        raw_hash = sha256(path.read_bytes()).hexdigest()
        dataset = self._load_path(path)
        return FetchedFeed(
            dataset=dataset,
            uri=f"feed://{self.feed_id}/{fid}",
            raw_sha256=raw_hash,
            fetched_at=_iso_utc(clock()),
            bar_close_rule=self.bar_close_rule,
        )


class SimulatedFeed(DataFeed):
    """Deterministic fixture feed for evals and CI: maps opaque series_id -> DataFrame (or factory)."""

    def __init__(self, feed_id, series, *, description="Simulated deterministic feed", bar_close_rule=None):
        super().__init__(feed_id, description, bar_close_rule=bar_close_rule)
        for sid in series:
            if not isinstance(sid, str) or not FILE_ID_RE.match(sid):
                raise ValueError(f"invalid series_id: {sid!r}")
        self._series = dict(series)

    def _frame(self, series_id):
        item = self._series[series_id]
        frame = item() if callable(item) else item
        return frame.copy()

    @staticmethod
    def _raw_hash(frame):
        blob = frame.to_csv(index=False, lineterminator="\n").encode("utf-8")
        return sha256(blob).hexdigest()

    def describe(self):
        items = []
        for sid in sorted(self._series):
            frame = self._frame(sid)
            items.append({
                "series_id": sid,
                "raw_sha256": self._raw_hash(frame),
                "profile": safe_frame_profile(frame),
            })
        return {
            "feed_id": self.feed_id,
            "description": self.description,
            "bar_close_rule": self.bar_close_rule,
            "param_schema": {"series_id": "opaque series_id from series[]"},
            "series": items,
        }

    def validate_params(self, params):
        if not isinstance(params, dict) or set(params) != {"series_id"}:
            raise FeedError("SimulatedFeed requires exactly {'series_id': <id>}")
        sid = params.get("series_id")
        if not isinstance(sid, str) or not FILE_ID_RE.match(sid):
            raise FeedError(f"invalid series_id: {sid!r}")
        if sid not in self._series:
            raise FeedError(f"series_id {sid!r} is not in feed {self.feed_id!r}")

    def fetch(self, params, *, clock=time.time):
        self.validate_params(params)
        sid = params["series_id"]
        frame = self._frame(sid)
        raw_hash = self._raw_hash(frame)
        ds = QuantDataset(data=frame, metadata={"feed_id": self.feed_id, "series_id": sid})
        return FetchedFeed(
            dataset=ds,
            uri=f"feed://{self.feed_id}/{sid}",
            raw_sha256=raw_hash,
            fetched_at=_iso_utc(clock()),
            bar_close_rule=self.bar_close_rule,
        )


class FeedRegistry:
    """Host-owned allowlist of feeds the Data Agent may choose from."""

    def __init__(self, feeds=()):
        self._feeds = {}
        for feed in feeds:
            self.register(feed)

    def register(self, feed):
        if not isinstance(feed, DataFeed):
            raise TypeError("expected DataFeed")
        if feed.feed_id in self._feeds:
            raise ValueError(f"feed already registered: {feed.feed_id!r}")
        self._feeds[feed.feed_id] = feed
        return self

    def get(self, feed_id):
        if feed_id not in self._feeds:
            raise FeedError(f"feed {feed_id!r} is not registered")
        return self._feeds[feed_id]

    def feeds(self):
        return tuple(self._feeds[k] for k in sorted(self._feeds))

    def describe(self):
        return [feed.describe() for feed in self.feeds()]


__all__ = [
    "COLUMN_NAME_RE",
    "DataFeed",
    "FILE_ID_RE",
    "FeedError",
    "FeedRegistry",
    "FetchedFeed",
    "LocalFeed",
    "SYMBOL_RE",
    "SimulatedFeed",
    "safe_frame_profile",
]
