"""Data agent policy (roadmap Phase 11, ADR-024): every (tune) threshold in configs/data_policy.json."""
from dataclasses import dataclass
import json
from math import isfinite
from pathlib import Path
import re

CONFIG_PATH = Path(__file__).resolve().parents[4] / "configs" / "data_policy.json"
_UTC_TIME_RULE = re.compile(r"^utc_time:(\d{2}):(\d{2}):(\d{2})$")


def validate_bar_close_rule(rule):
    """Validate a host bar_close_rule: 'end_of_utc_day', 'timestamp', or 'utc_time:HH:MM:SS'."""
    if rule in ("end_of_utc_day", "timestamp"):
        return rule
    if isinstance(rule, str):
        match = _UTC_TIME_RULE.match(rule)
        if match is not None:
            hh, mm, ss = (int(x) for x in match.groups())
            if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
                return rule
    raise ValueError(
        f"bar_close_rule must be 'end_of_utc_day', 'timestamp', or 'utc_time:HH:MM:SS', got {rule!r}"
    )


def _pos_int(name, value):
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")


def _finite_float(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")


@dataclass(frozen=True)
class DataPolicy:
    max_intake_attempts: int = 2
    max_symbols: int = 1
    min_total_bars: int = 120
    min_train_bars: int = 80
    min_test_bars: int = 40
    min_test_fraction: float = 0.15
    max_test_fraction: float = 0.40
    default_test_fraction: float = 0.25
    max_missing_fraction: float = 0.0
    max_abs_daily_return: float = 0.50
    max_gap_days: int = 7
    bar_close_rule: str = "end_of_utc_day"
    recipe_threshold: int = 3
    recipes: tuple = ()
    version: str = "1"

    def __post_init__(self):
        for name in (
            "max_intake_attempts",
            "max_symbols",
            "min_total_bars",
            "min_train_bars",
            "min_test_bars",
            "max_gap_days",
            "recipe_threshold",
        ):
            _pos_int(name, getattr(self, name))
        if self.min_train_bars + self.min_test_bars > self.min_total_bars:
            raise ValueError("min_train_bars + min_test_bars cannot exceed min_total_bars")
        for name in (
            "min_test_fraction",
            "max_test_fraction",
            "default_test_fraction",
            "max_missing_fraction",
            "max_abs_daily_return",
        ):
            _finite_float(name, getattr(self, name))
        if not (0 < self.min_test_fraction <= self.default_test_fraction <= self.max_test_fraction < 1):
            raise ValueError("test fractions must satisfy 0 < min <= default <= max < 1")
        if not 0 <= self.max_missing_fraction <= 1:
            raise ValueError("max_missing_fraction must lie in [0, 1]")
        if self.max_abs_daily_return <= 0:
            raise ValueError("max_abs_daily_return must be positive")
        validate_bar_close_rule(self.bar_close_rule)
        recipes = tuple(self.recipes)
        keys = set()
        for item in recipes:
            if not isinstance(item, dict):
                raise ValueError("each recipe must be an object")
            for req in ("key", "dataset_id", "feed_id", "description"):
                if not isinstance(item.get(req), str) or not item[req].strip():
                    raise ValueError(f"recipe requires non-empty string {req!r}")
            if not isinstance(item.get("feed_params", {}), dict):
                raise ValueError("recipe feed_params must be an object")
            if item.get("bar_close_rule") is not None:
                validate_bar_close_rule(item["bar_close_rule"])
            if item["key"] in keys:
                raise ValueError(f"duplicate recipe key: {item['key']!r}")
            keys.add(item["key"])
        object.__setattr__(self, "recipes", recipes)
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("policy version is required")

    def recipe(self, key):
        return next((r for r in self.recipes if r["key"] == key), None) if key else None

    @classmethod
    def from_dict(cls, data):
        return cls(
            max_intake_attempts=data.get("max_intake_attempts", 2),
            max_symbols=data.get("max_symbols", 1),
            min_total_bars=data.get("min_total_bars", 120),
            min_train_bars=data.get("min_train_bars", 80),
            min_test_bars=data.get("min_test_bars", 40),
            min_test_fraction=data.get("min_test_fraction", 0.15),
            max_test_fraction=data.get("max_test_fraction", 0.40),
            default_test_fraction=data.get("default_test_fraction", 0.25),
            max_missing_fraction=data.get("max_missing_fraction", 0.0),
            max_abs_daily_return=data.get("max_abs_daily_return", 0.50),
            max_gap_days=data.get("max_gap_days", 7),
            bar_close_rule=data.get("bar_close_rule", "end_of_utc_day"),
            recipe_threshold=data.get("recipe_threshold", 3),
            recipes=tuple(data.get("recipes", ())),
            version=str(data.get("version", "1")),
        )

    @classmethod
    def from_file(cls, path=CONFIG_PATH):
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


__all__ = ["CONFIG_PATH", "DataPolicy", "validate_bar_close_rule"]
