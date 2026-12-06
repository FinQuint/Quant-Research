from collections.abc import Iterable
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from .base import PipelineStage
from .context import PipelineContext


@dataclass(frozen=True)
class PipelineResult:
    data: Any
    context: PipelineContext


class QuantPipeline:
    def __init__(
        self,
        name: str = "quant_pipeline",
        *,
        continue_on_error: bool = False,
        strict_contracts: bool = False,
    ):
        self.name = name
        self.continue_on_error = continue_on_error
        self.strict_contracts = strict_contracts
        self.stages: list[PipelineStage] = []

    def add(self, stage: PipelineStage) -> "QuantPipeline":
        self.stages.append(stage)
        return self

    def validate_contracts(self, initial_keys: Iterable[str] = ()) -> list[str]:
        """Check that every stage's declared required_context_keys is satisfied before it runs."""
        available = set(initial_keys)
        problems: list[str] = []
        for idx, stage in enumerate(self.stages):
            missing = [k for k in stage.required_context_keys if k not in available]
            if missing:
                problems.append(
                    f"stage {idx} ({stage.name}) requires missing context keys: {', '.join(missing)}"
                )
            available.update(stage.produced_context_keys)
        return problems

    @staticmethod
    def _metric_key(metrics: dict[str, Any], stage_name: str) -> str:
        if stage_name not in metrics:
            return stage_name
        suffix = 2
        while f"{stage_name}#{suffix}" in metrics:
            suffix += 1
        return f"{stage_name}#{suffix}"

    def run(self, data: Any = None, context: PipelineContext | None = None) -> PipelineResult:
        context = context or PipelineContext()
        context.metadata["pipeline_name"] = self.name
        if self.strict_contracts:
            problems = self.validate_contracts(context.results.keys())
            if problems:
                raise ValueError("; ".join(problems))
        for idx, stage in enumerate(self.stages):
            started = perf_counter()
            status = "success"
            error_msg: str | None = None
            try:
                data = stage.run(data, context)
            except Exception as exc:
                status = "failed"
                error_msg = str(exc)
                context.errors.append({"stage": stage.name, "error": error_msg})
                if not self.continue_on_error:
                    raise
            finally:
                duration = perf_counter() - started
                metric_key = self._metric_key(context.metrics, stage.name)
                entry = {
                    "duration_seconds": duration,
                    "status": status,
                }
                context.metrics[metric_key] = entry
                history_entry = {
                    "index": idx,
                    "stage": stage.name,
                    "metric_key": metric_key,
                    **entry,
                }
                if error_msg is not None:
                    history_entry["error"] = error_msg
                context.stage_history.append(history_entry)
        return PipelineResult(data=data, context=context)

