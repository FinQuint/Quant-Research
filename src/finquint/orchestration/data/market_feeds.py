"""Host-owned external market data feeds and offline recording wrapper (Phase 12).

Zero new runtime dependencies (Python stdlib urllib + json + pandas). Security invariants (ADR-024):
- The Data Agent selects only from host-allowlisted opaque instrument_ids (FILE_ID_RE).
- URLs, hostnames, query templates, timeouts, rate limits, and byte caps are owned by the host.
- describe() returns declared host metadata (and safe_frame_profile once cached), never making live
  network calls and never exposing raw data rows or credentials.
- RecordedFeed wraps any DataFeed to record raw responses for deterministic offline CI replay with
  SHA-256 verification on replay.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import time
from urllib import parse as urlparse
from urllib import request as urlrequest

import pandas as pd

from finquint.autonomous.models import canonical
from finquint.data.dataset import QuantDataset

from .feeds import DataFeed, FILE_ID_RE, FeedError, FetchedFeed, SYMBOL_RE, _iso_utc, safe_frame_profile

VENDOR_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._^-]{1,32}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_MAX_BYTES = 5 * 1024 * 1024   # 5 MiB cap per response
DEFAULT_MIN_INTERVAL_SECONDS = 1.0
DEFAULT_USER_AGENT = "FinQuint-QuantResearch/1.0 (governed-data-feed)"

_PROVIDERS = ("stooq", "yahoo")
_ALLOWED_HOSTS = {
    "stooq": frozenset({"stooq.com"}),
    "yahoo": frozenset({"query1.finance.yahoo.com", "query2.finance.yahoo.com"}),
}


@dataclass(frozen=True)
class MarketInstrument:
    """One host-allowlisted market instrument exposed to the Data Agent by opaque instrument_id."""

    instrument_id: str
    symbol: str
    vendor_symbol: str
    description: str
    asset_class: str = "equity"
    frequency: str = "1d"
    start_date: str | None = None
    end_date: str | None = None

    def __post_init__(self):
        if not isinstance(self.instrument_id, str) or not FILE_ID_RE.match(self.instrument_id):
            raise ValueError(f"invalid instrument_id: {self.instrument_id!r}")
        if not isinstance(self.symbol, str) or not SYMBOL_RE.match(self.symbol):
            raise ValueError(f"invalid symbol: {self.symbol!r}")
        if not isinstance(self.vendor_symbol, str) or not VENDOR_SYMBOL_RE.match(self.vendor_symbol):
            raise ValueError(f"invalid vendor_symbol: {self.vendor_symbol!r}")
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("instrument description is required")
        for label, value in (("start_date", self.start_date), ("end_date", self.end_date)):
            if value is not None:
                if not isinstance(value, str) or not ISO_DATE_RE.match(value):
                    raise ValueError(f"{label} must be YYYY-MM-DD, got {value!r}")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must be <= end_date")


def _filter_dates(frame, start_date, end_date):
    if frame.empty or (start_date is None and end_date is None):
        return frame
    mask = pd.Series(True, index=frame.index)
    if start_date is not None:
        mask &= frame["timestamp"] >= start_date
    if end_date is not None:
        mask &= frame["timestamp"] <= end_date
    return frame.loc[mask].reset_index(drop=True)


def parse_stooq_csv(raw_bytes, symbol, *, start_date=None, end_date=None):
    """Parse a Stooq daily CSV payload into a daily-bar DataFrame. Fails closed on HTML/error text."""
    if not isinstance(symbol, str) or not SYMBOL_RE.match(symbol):
        raise FeedError(f"invalid symbol: {symbol!r}")
    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
        raise FeedError("stooq response is empty")
    try:
        text = bytes(raw_bytes).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FeedError(f"stooq response is not valid UTF-8: {exc}") from exc
    stripped = text.strip()
    if not stripped:
        raise FeedError("stooq response is empty")
    lower = stripped.lower()
    if (
        lower.startswith("<!doctype")
        or lower.startswith("<html")
        or "exceeded the daily hits limit" in lower
        or stripped == "No data"
    ):
        raise FeedError("stooq returned an error or rate-limit response instead of CSV bars")
    try:
        raw = pd.read_csv(io.StringIO(stripped))
    except Exception as exc:
        raise FeedError(f"failed to parse stooq CSV: {exc}") from exc
    cols = {str(c).strip().lower(): c for c in raw.columns}
    missing = [name for name in ("date", "open", "close") if name not in cols]
    if missing:
        raise FeedError(f"stooq CSV missing required columns: {missing}")
    if raw.empty:
        raise FeedError("stooq CSV contains zero rows")
    dates = pd.to_datetime(raw[cols["date"]], utc=True, errors="coerce")
    if dates.isna().any():
        raise FeedError("stooq CSV contains unparseable dates")
    out = pd.DataFrame({
        "timestamp": dates.dt.strftime("%Y-%m-%d"),
        "symbol": symbol,
        "open": pd.to_numeric(raw[cols["open"]], errors="coerce"),
        "close": pd.to_numeric(raw[cols["close"]], errors="coerce"),
    })
    for optional in ("high", "low", "volume"):
        if optional in cols:
            out[optional] = pd.to_numeric(raw[cols[optional]], errors="coerce")
    out = _filter_dates(out, start_date, end_date)
    if out.empty:
        raise FeedError("stooq CSV has zero rows after date filter")
    return out


def parse_yahoo_chart_json(raw_bytes, symbol, *, start_date=None, end_date=None):
    """Parse a Yahoo Finance v8 chart JSON payload into a daily-bar DataFrame. Fails closed on errors."""
    if not isinstance(symbol, str) or not SYMBOL_RE.match(symbol):
        raise FeedError(f"invalid symbol: {symbol!r}")
    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
        raise FeedError("yahoo response is empty")
    try:
        payload = json.loads(bytes(raw_bytes).decode("utf-8"))
    except Exception as exc:
        raise FeedError(f"failed to parse yahoo JSON: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("chart"), dict):
        raise FeedError("yahoo JSON missing chart object")
    chart = payload["chart"]
    if chart.get("error"):
        raise FeedError(f"yahoo chart error: {chart['error']}")
    results = chart.get("result")
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise FeedError("yahoo chart returned no result")
    first = results[0]
    timestamps = first.get("timestamp")
    indicators = first.get("indicators") or {}
    quotes = indicators.get("quote") if isinstance(indicators, dict) else None
    if not isinstance(timestamps, list) or not timestamps or not isinstance(quotes, list) or not quotes:
        raise FeedError("yahoo chart missing timestamps or quote series")
    quote = quotes[0]
    if not isinstance(quote, dict) or "open" not in quote or "close" not in quote:
        raise FeedError("yahoo quote series missing open/close")
    opens = quote["open"]
    closes = quote["close"]
    if not (isinstance(opens, list) and isinstance(closes, list) and len(opens) == len(timestamps) == len(closes)):
        raise FeedError("yahoo quote series lengths do not match timestamps")
    optional_cols = {}
    for opt in ("high", "low", "volume"):
        vals = quote.get(opt)
        if isinstance(vals, list) and len(vals) == len(timestamps):
            optional_cols[opt] = vals
    rows = []
    for idx, ts in enumerate(timestamps):
        if ts is None:
            raise FeedError("yahoo chart contains null timestamp")
        day = datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d")
        row = {
            "timestamp": day,
            "symbol": symbol,
            "open": opens[idx],
            "close": closes[idx],
        }
        for opt, vals in optional_cols.items():
            row[opt] = vals[idx]
        rows.append(row)
    out = pd.DataFrame(rows)
    for num_col in ("open", "close", *optional_cols.keys()):
        out[num_col] = pd.to_numeric(out[num_col], errors="coerce")
    out = _filter_dates(out, start_date, end_date)
    if out.empty:
        raise FeedError("yahoo chart has zero rows after date filter")
    return out


def _default_transport(url, headers, timeout, max_bytes):
    parsed = urlparse.urlparse(url)
    if parsed.scheme != "https":
        raise FeedError(f"refusing non-HTTPS URL scheme: {parsed.scheme!r}")
    req = urlrequest.Request(url, headers=dict(headers), method="GET")
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            chunk = resp.read(max_bytes + 1)
    except Exception as exc:
        raise FeedError(f"HTTP fetch failed: {exc}") from exc
    if len(chunk) > max_bytes:
        raise FeedError(f"HTTP response exceeds max_bytes limit ({max_bytes})")
    return chunk


def _iso_to_epoch(date_text, *, end_of_day=False):
    dt = datetime.strptime(date_text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if end_of_day:
        return int(dt.timestamp()) + 86399
    return int(dt.timestamp())


class HttpMarketFeed(DataFeed):
    """Host-owned read-only HTTPS market data feed (Stooq or Yahoo daily bars).

    Agents select only opaque `instrument_id`s from the host allowlist. Network fetches are
    rate-limited, HTTPS-only against provider-pinned hosts, size-capped, and never called during
    describe(). Pass `transport(url, headers, timeout) -> bytes` in tests or offline wrappers.
    """

    def __init__(
        self,
        feed_id,
        instruments,
        *,
        provider="stooq",
        description="Read-only external daily market data feed",
        bar_close_rule="end_of_utc_day",
        timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
        max_bytes=DEFAULT_MAX_BYTES,
        min_interval_seconds=DEFAULT_MIN_INTERVAL_SECONDS,
        transport=None,
        sleep=time.sleep,
        monotonic=time.monotonic,
    ):
        super().__init__(feed_id, description, bar_close_rule=bar_close_rule)
        if provider not in _PROVIDERS:
            raise ValueError(f"unsupported provider {provider!r}; choose from {_PROVIDERS}")
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if not isinstance(max_bytes, int) or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        if not isinstance(min_interval_seconds, (int, float)) or min_interval_seconds < 0:
            raise ValueError("min_interval_seconds must be >= 0")
        allowed = {}
        for item in instruments:
            if not isinstance(item, MarketInstrument):
                raise TypeError("instruments must contain MarketInstrument instances")
            if item.instrument_id in allowed:
                raise ValueError(f"duplicate instrument_id: {item.instrument_id!r}")
            allowed[item.instrument_id] = item
        if not allowed:
            raise ValueError("HttpMarketFeed requires at least one MarketInstrument")
        self.provider = provider
        self._instruments = allowed
        self.timeout_seconds = float(timeout_seconds)
        self.max_bytes = max_bytes
        self.min_interval_seconds = float(min_interval_seconds)
        self._transport = transport
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_request_at = None
        self._profiles = {}

    def _build_url(self, inst):
        quoted = urlparse.quote(inst.vendor_symbol, safe="")
        if self.provider == "stooq":
            url = f"https://stooq.com/q/d/l/?s={quoted}&i=d"
            if inst.start_date:
                url += f"&d1={inst.start_date.replace('-', '')}"
            if inst.end_date:
                url += f"&d2={inst.end_date.replace('-', '')}"
        else:
            params = {"interval": "1d"}
            if inst.start_date or inst.end_date:
                start_epoch = _iso_to_epoch(inst.start_date or "2015-01-01")
                end_epoch = _iso_to_epoch(inst.end_date, end_of_day=True) if inst.end_date else int(time.time())
                params["period1"] = str(start_epoch)
                params["period2"] = str(end_epoch)
            else:
                params["range"] = "2y"
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quoted}?{urlparse.urlencode(params)}"
        parsed = urlparse.urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS[self.provider]:
            raise FeedError(f"disallowed target host for provider {self.provider!r}: {parsed.hostname!r}")
        return url

    def _rate_limit(self):
        if self.min_interval_seconds <= 0 or self._last_request_at is None:
            return
        elapsed = self._monotonic() - self._last_request_at
        if elapsed < self.min_interval_seconds:
            self._sleep(self.min_interval_seconds - elapsed)

    def _get(self, url):
        self._rate_limit()
        headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "text/csv,application/json;q=0.9,*/*;q=0.1"}
        try:
            if self._transport is not None:
                raw = self._transport(url, headers, self.timeout_seconds)
            else:
                raw = _default_transport(url, headers, self.timeout_seconds, self.max_bytes)
        finally:
            self._last_request_at = self._monotonic()
        if not isinstance(raw, (bytes, bytearray)):
            raise FeedError("transport must return bytes")
        if len(raw) > self.max_bytes:
            raise FeedError(f"HTTP response exceeds max_bytes limit ({self.max_bytes})")
        return bytes(raw)

    def _parse(self, raw_bytes, inst):
        if self.provider == "stooq":
            return parse_stooq_csv(raw_bytes, inst.symbol, start_date=inst.start_date, end_date=inst.end_date)
        return parse_yahoo_chart_json(raw_bytes, inst.symbol, start_date=inst.start_date, end_date=inst.end_date)

    def describe(self):
        items = []
        for iid in sorted(self._instruments):
            inst = self._instruments[iid]
            entry = {
                "instrument_id": inst.instrument_id,
                "symbol": inst.symbol,
                "asset_class": inst.asset_class,
                "frequency": inst.frequency,
                "description": inst.description,
                "start_date": inst.start_date,
                "end_date": inst.end_date,
                "expected_columns": ["timestamp", "symbol", "open", "close"],
            }
            if iid in self._profiles:
                entry["profile"] = self._profiles[iid]
            items.append(entry)
        return {
            "feed_id": self.feed_id,
            "provider": self.provider,
            "description": self.description,
            "bar_close_rule": self.bar_close_rule,
            "param_schema": {"instrument_id": "opaque instrument_id from instruments[]"},
            "instruments": items,
        }

    def validate_params(self, params):
        if not isinstance(params, dict) or set(params) != {"instrument_id"}:
            raise FeedError("HttpMarketFeed requires exactly {'instrument_id': <id>}")
        iid = params.get("instrument_id")
        if not isinstance(iid, str) or not FILE_ID_RE.match(iid):
            raise FeedError(f"invalid instrument_id: {iid!r}")
        if iid not in self._instruments:
            raise FeedError(f"instrument_id {iid!r} is not in feed {self.feed_id!r}")

    def fetch(self, params, *, clock=time.time):
        self.validate_params(params)
        iid = params["instrument_id"]
        inst = self._instruments[iid]
        url = self._build_url(inst)
        raw_bytes = self._get(url)
        frame = self._parse(raw_bytes, inst)
        self._profiles[iid] = safe_frame_profile(frame)
        raw_hash = sha256(raw_bytes).hexdigest()
        ds = QuantDataset(
            data=frame,
            metadata={
                "feed_id": self.feed_id,
                "provider": self.provider,
                "instrument_id": iid,
                "symbol": inst.symbol,
            },
        )
        return FetchedFeed(
            dataset=ds,
            uri=f"feed://{self.feed_id}/{iid}",
            raw_sha256=raw_hash,
            fetched_at=_iso_utc(clock()),
            bar_close_rule=self.bar_close_rule,
        )


class RecordedFeed(DataFeed):
    """Record/replay wrapper around any DataFeed for deterministic offline CI and demos.

    - Recording mode (`RecordedFeed.recording(inner)`): delegates to `inner`, captures each fetch's
      DataFrame CSV, `raw_sha256`, `uri`, `fetched_at`, and `bar_close_rule`, and writes a snapshot
      JSON via `save(path)`.
    - Replay mode (`RecordedFeed.load(path)`): serves recorded fetches with zero network/disk I/O to
      the upstream source and re-checks the snapshot frame SHA-256 on every fetch (fails closed on
      tampering).
    """

    def __init__(self, feed_id, description, *, bar_close_rule=None, inner=None, manifest=None, entries=None):
        super().__init__(feed_id, description, bar_close_rule=bar_close_rule)
        self._inner = inner
        self._manifest = manifest
        self._entries = dict(entries or {})

    @classmethod
    def recording(cls, inner):
        if not isinstance(inner, DataFeed):
            raise TypeError("inner must be a DataFeed")
        return cls(
            inner.feed_id,
            inner.description,
            bar_close_rule=inner.bar_close_rule,
            inner=inner,
            manifest=inner.describe(),
        )

    @classmethod
    def load(cls, path, *, feed_id=None, description=None):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        fid = feed_id or data["feed_id"]
        desc = description or data["description"]
        manifest = dict(data["manifest"])
        manifest["feed_id"] = fid
        manifest["description"] = desc
        return cls(
            fid,
            desc,
            bar_close_rule=data.get("bar_close_rule"),
            inner=None,
            manifest=manifest,
            entries=data["entries"],
        )

    def describe(self):
        if self._manifest is None and self._inner is not None:
            self._manifest = self._inner.describe()
        return json.loads(json.dumps(self._manifest))

    def validate_params(self, params):
        if self._inner is not None:
            return self._inner.validate_params(params)
        if not isinstance(params, dict):
            raise FeedError("feed params must be a JSON object")
        key = canonical(params)
        if key not in self._entries:
            raise FeedError(f"no recorded feed response for params {params!r} in feed {self.feed_id!r}")

    def fetch(self, params, *, clock=time.time):
        if self._inner is not None:
            fetched = self._inner.fetch(params, clock=clock)
            csv_text = fetched.dataset.data.to_csv(index=False, lineterminator="\n")
            key = canonical(params)
            self._entries[key] = {
                "params": params,
                "uri": fetched.uri,
                "raw_sha256": fetched.raw_sha256,
                "frame_sha256": sha256(csv_text.encode("utf-8")).hexdigest(),
                "fetched_at": fetched.fetched_at,
                "bar_close_rule": fetched.bar_close_rule,
                "metadata": dict(fetched.dataset.metadata),
                "csv": csv_text,
            }
            return fetched
        self.validate_params(params)
        entry = self._entries[canonical(params)]
        csv_text = entry["csv"]
        actual_hash = sha256(csv_text.encode("utf-8")).hexdigest()
        if actual_hash != entry["frame_sha256"]:
            raise FeedError(f"recorded feed snapshot integrity check failed for {entry['uri']!r}")
        frame = pd.read_csv(io.StringIO(csv_text))
        ds = QuantDataset(data=frame, metadata=dict(entry.get("metadata") or {}))
        return FetchedFeed(
            dataset=ds,
            uri=entry["uri"],
            raw_sha256=entry["raw_sha256"],
            fetched_at=entry["fetched_at"],
            bar_close_rule=entry.get("bar_close_rule", self.bar_close_rule),
        )

    def save(self, path):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "feed_id": self.feed_id,
            "description": self.description,
            "bar_close_rule": self.bar_close_rule,
            "manifest": self._manifest if self._manifest is not None else self.describe(),
            "entries": self._entries,
        }
        target.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return target


__all__ = [
    "DEFAULT_MAX_BYTES",
    "DEFAULT_MIN_INTERVAL_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "HttpMarketFeed",
    "MarketInstrument",
    "RecordedFeed",
    "VENDOR_SYMBOL_RE",
    "parse_stooq_csv",
    "parse_yahoo_chart_json",
]
