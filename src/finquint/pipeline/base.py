from abc import ABC, abstractmethod
from typing import Any

from .context import PipelineContext


class PipelineStage(ABC):
    """A composable unit of work in a quantitative research pipeline."""

    name = "unnamed_stage"
    required_context_keys: tuple[str, ...] = ()
    produced_context_keys: tuple[str, ...] = ()

    @abstractmethod
    def run(self, data: Any, context: PipelineContext) -> Any:
        """Transform data and/or add values to the shared context."""

