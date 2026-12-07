"""Dynamic SQLite dataset catalog & composite catalog (roadmap Phase 11, ADR-024, spec v0.9.2).

SQLiteDatasetCatalog stores metadata in `catalog_datasets` and immutable canonical CSV bytes at
`<datasets_dir>/<sha256>.csv` (re-hashed on every load()). Passing intake bytes are quarantined at
`<datasets_dir>/pending/<sha256>.csv` (same volume, so os.replace is atomic on publish, R4).

CompositeDatasetCatalog composes static FileDatasetCatalog (configs/datasets.json, untouched and
protected) with SQLiteDatasetCatalog under disjoint dataset IDs (R2).
"""
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sqlite3
import threading
import time

import pandas as pd

from finquint.autonomous.models import canonical

from ..planning.catalog import DatasetCatalog, DatasetEntry, DatasetError
from ..verify.invariants import SplitManifest

_SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_datasets (
    dataset_id TEXT NOT NULL,
    version TEXT NOT NULL,
    version_num INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    split_digest TEXT NOT NULL,
    symbols TEXT NOT NULL,
    description TEXT NOT NULL,
    split TEXT NOT NULL,
    feed_id TEXT NOT NULL,
    uri TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    bar_close_rule TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (dataset_id, version)
);
"""


class TamperedPendingError(PermissionError):
    """Quarantined canonical bytes are missing or do not match the approved SHA-256 (BLOCK, R4)."""


class StaleIntakeError(PermissionError):
    """The dataset's latest version moved after the intake was checked and approved (BLOCK).

    The checks, the unchanged-content comparison (R3) and the anchored split (R8) were computed
    against the version that was latest at check time; publishing on top of a newer one would
    register bytes nobody compared with it."""


_ANY = object()


class SQLiteDatasetCatalog(DatasetCatalog):
    """Content-addressed, versioned dataset catalog backed by SQLite + immutable CSV files."""

    def __init__(self, connection, datasets_dir, *, clock=time.time):
        self.db = connection
        self.datasets_dir = Path(datasets_dir).resolve()
        self.pending_dir = self.datasets_dir / "pending"
        self.clock = clock
        self._owner_thread = threading.get_ident()
        self._lock = threading.RLock()
        row = self.db.execute("PRAGMA database_list").fetchone()
        self._db_path = row[2] if row and row[2] else None
        self.datasets_dir.mkdir(parents=True, exist_ok=True)
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        self.db.executescript(_SCHEMA)
        self.db.commit()
        self._cache = self._query_entries(self.db)

    def _query_entries(self, conn):
        rows = conn.execute(
            "SELECT dataset_id, version, sha256, symbols, description, split "
            "FROM catalog_datasets ORDER BY dataset_id, version_num"
        ).fetchall()
        return tuple(self._entry_from_row(r) for r in rows)

    def _entry_from_row(self, row):
        dataset_id, version, digest, symbols, description, split_json = row
        return DatasetEntry(
            dataset_id=dataset_id,
            version=version,
            path=f"{digest}.csv",
            sha256=digest,
            symbols=tuple(json.loads(symbols)),
            description=description,
            split=SplitManifest.from_dict(json.loads(split_json)),
        )

    def entries(self):
        if threading.get_ident() == self._owner_thread:
            items = self._query_entries(self.db)
            with self._lock:
                self._cache = items
            return items
        if self._db_path:
            conn = sqlite3.connect(self._db_path)
            try:
                return self._query_entries(conn)
            finally:
                conn.close()
        with self._lock:
            return self._cache

    def latest_versions(self):
        return {e.dataset_id: e.version for e in self.latest_entries()}

    def pending_path(self, digest):
        return self.pending_dir / f"{digest}.csv"

    def published_path(self, digest):
        return self.datasets_dir / f"{digest}.csv"

    def stage_pending(self, canonical_bytes, digest):
        """Write canonical bytes to content-addressed quarantine on the same volume (R4)."""
        actual = sha256(canonical_bytes).hexdigest()
        if actual != digest:
            raise ValueError(f"canonical bytes hash {actual[:12]} does not match {digest[:12]}")
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        target = self.pending_path(digest)
        tmp = self.pending_dir / f".{digest}.{os.getpid()}.tmp"
        tmp.write_bytes(canonical_bytes)
        os.replace(tmp, target)
        return target

    def publish_pending(
        self,
        dataset_id,
        digest,
        *,
        split,
        symbols,
        description,
        feed_id,
        uri,
        raw_sha256,
        fetched_at,
        bar_close_rule,
        created_at=None,
        base_version=_ANY,
    ):
        """Atomically move verified quarantined bytes to published store and insert next version.

        Returns (DatasetEntry, created: bool). If latest already has the same SHA-256 (R3),
        returns (latest, False) without creating a new version. Raises TamperedPendingError if
        quarantine bytes are missing or modified (R4). Raises StaleIntakeError if base_version is
        given (None = no version yet) and the dataset's latest version is no longer that version.
        """
        if not isinstance(split, SplitManifest):
            split = SplitManifest.from_dict(split)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT version_num, dataset_id, version, sha256, symbols, description, split "
                "FROM catalog_datasets WHERE dataset_id=? ORDER BY version_num DESC LIMIT 1",
                (dataset_id,),
            ).fetchone()
            if base_version is not _ANY and (row[2] if row is not None else None) != base_version:
                raise StaleIntakeError(
                    f"{dataset_id}: latest version is {row[2] if row is not None else 'none'}, but the intake "
                    f"was checked against {base_version if base_version is not None else 'none'}; re-run the intake"
                )
            if row is not None and row[3] == digest:
                # Defensive R3 no-op inside the tool: identical canonical content.
                pending = self.pending_path(digest)
                if pending.exists():
                    pending.unlink()
                return self._entry_from_row(row[1:]), False

            pending = self.pending_path(digest)
            final = self.published_path(digest)
            if pending.is_file():
                actual = sha256(pending.read_bytes()).hexdigest()
                if actual != digest:
                    raise TamperedPendingError(
                        f"quarantine file {pending.name} hash {actual[:12]} does not match approved {digest[:12]}"
                    )
                os.replace(pending, final)
            elif final.is_file():
                actual = sha256(final.read_bytes()).hexdigest()
                if actual != digest:
                    raise TamperedPendingError(
                        f"published file {final.name} hash {actual[:12]} does not match approved {digest[:12]}"
                    )
            else:
                raise TamperedPendingError(f"quarantine file for approved sha256 {digest[:12]} is missing")

            next_num = (row[0] + 1) if row is not None else 1
            version = str(next_num)
            now = float(self.clock() if created_at is None else created_at)
            self.db.execute(
                "INSERT INTO catalog_datasets (dataset_id, version, version_num, sha256, split_digest, "
                "symbols, description, split, feed_id, uri, raw_sha256, fetched_at, bar_close_rule, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    dataset_id,
                    version,
                    next_num,
                    digest,
                    split.digest(),
                    canonical(list(symbols)),
                    description,
                    canonical(split.to_dict()),
                    feed_id,
                    uri,
                    raw_sha256,
                    fetched_at,
                    bar_close_rule,
                    now,
                ),
            )
        return self.get(f"{dataset_id}@{version}"), True

    def provenance(self, ref):
        entry = self.get(ref)
        row = self.db.execute(
            "SELECT feed_id, uri, raw_sha256, fetched_at, bar_close_rule, split_digest, created_at "
            "FROM catalog_datasets WHERE dataset_id=? AND version=?",
            (entry.dataset_id, entry.version),
        ).fetchone()
        if row is None:
            return None
        return {
            "ref": entry.ref,
            "sha256": entry.sha256,
            "feed_id": row[0],
            "uri": row[1],
            "raw_sha256": row[2],
            "fetched_at": row[3],
            "bar_close_rule": row[4],
            "split_digest": row[5],
            "created_at": row[6],
        }

    def _read(self, entry):
        path = self.published_path(entry.sha256)
        if not path.is_file():
            raise DatasetError(f"{entry.ref}: published file is missing")
        data = path.read_bytes()
        actual = sha256(data).hexdigest()
        if actual != entry.sha256:
            raise DatasetError(f"{entry.ref}: content hash {actual[:12]} does not match the catalog")
        return pd.read_csv(io.BytesIO(data))


class CompositeDatasetCatalog(DatasetCatalog):
    """Composes static FileDatasetCatalog + dynamic SQLiteDatasetCatalog with disjoint IDs (R2)."""

    def __init__(self, static, dynamic):
        self.static = static
        self.dynamic = dynamic
        self._check_disjoint()

    def _static_ids(self):
        return {e.dataset_id for e in self.static.entries()}

    def is_static_id(self, dataset_id):
        return dataset_id in self._static_ids()

    def _check_disjoint(self):
        overlap = self._static_ids() & {e.dataset_id for e in self.dynamic.entries()}
        if overlap:
            raise DatasetError(f"dynamic catalog collides with static dataset IDs: {sorted(overlap)}")

    def entries(self):
        self._check_disjoint()
        return tuple(self.static.entries()) + tuple(self.dynamic.entries())

    def latest_entry(self, dataset_id):
        if self.is_static_id(dataset_id):
            return self.static.latest_entry(dataset_id)
        return self.dynamic.latest_entry(dataset_id)

    def latest_entries(self):
        self._check_disjoint()
        merged = {e.dataset_id: e for e in (*self.static.latest_entries(), *self.dynamic.latest_entries())}
        return tuple(merged[k] for k in sorted(merged))

    def latest_versions(self):
        return {e.dataset_id: e.version for e in self.latest_entries()}

    def _read(self, entry):
        if self.is_static_id(entry.dataset_id):
            return self.static._read(entry)
        return self.dynamic._read(entry)


__all__ = ["CompositeDatasetCatalog", "SQLiteDatasetCatalog", "StaleIntakeError", "TamperedPendingError"]
