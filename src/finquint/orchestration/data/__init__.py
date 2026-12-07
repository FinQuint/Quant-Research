"""Governed data agent layer (roadmap Phase 11, ADR-024)."""
from .catalog import CompositeDatasetCatalog, SQLiteDatasetCatalog, TamperedPendingError
from .feeds import (
    COLUMN_NAME_RE,
    DataFeed,
    FILE_ID_RE,
    FeedError,
    FeedRegistry,
    FetchedFeed,
    LocalFeed,
    SYMBOL_RE,
    SimulatedFeed,
    safe_frame_profile,
)
from .intake import (
    DATA_ESCALATION,
    DATA_REVIEW_SYSTEM,
    DATA_SCHEMA,
    DATA_SYSTEM,
    DataOutcome,
    DataService,
    REGISTER_DATASET,
    intake_shape,
    make_register_tool,
)
from .policy import CONFIG_PATH, DataPolicy, validate_bar_close_rule
from .simulated import SimulatedDataAgent, SimulatedDataReviewer

__all__ = [
    "COLUMN_NAME_RE",
    "CONFIG_PATH",
    "CompositeDatasetCatalog",
    "DATA_ESCALATION",
    "DATA_REVIEW_SYSTEM",
    "DATA_SCHEMA",
    "DATA_SYSTEM",
    "DataFeed",
    "DataOutcome",
    "DataPolicy",
    "DataService",
    "FILE_ID_RE",
    "FeedError",
    "FeedRegistry",
    "FetchedFeed",
    "LocalFeed",
    "REGISTER_DATASET",
    "SQLiteDatasetCatalog",
    "SYMBOL_RE",
    "SimulatedDataAgent",
    "SimulatedDataReviewer",
    "SimulatedFeed",
    "TamperedPendingError",
    "intake_shape",
    "make_register_tool",
    "safe_frame_profile",
    "validate_bar_close_rule",
]
