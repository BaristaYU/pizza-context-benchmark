"""Pizza benchmark execution environment."""

from .environment import ToolError
from .grading import evaluate
from .task_inputs import build_task_input

__all__ = ["PizzaEnvironment", "ToolError", "evaluate", "build_task_input"]


def __getattr__(name):
    if name == "PizzaEnvironment":
        from .environment import PizzaEnvironment

        return PizzaEnvironment
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
